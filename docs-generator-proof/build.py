"""Stage the canonical developer docs and build them with Hugo + Hextra (SOP-DOC-000 §X)."""
from __future__ import annotations

from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import yaml
from jinja2 import Environment, FileSystemLoader

HERE = Path(__file__).resolve().parent
# Tests load this file by path, which does not put its directory on sys.path.
sys.path.insert(0, str(HERE))
from document_layout import arrange_document

ROOT = HERE.parent
DOCS = ROOT / 'docs'
CACHE = HERE / '.cache'
SITE = CACHE / 'hugo'
HUGO = CACHE / 'tools/bin/hugo'  # installed by bootstrap.py for this platform
EDIT_URL = 'https://github.com/timwonderer/classroom-token-hub/edit/main/docs/'

# Publication allowlist (SOP-DOC-000 §X): each root, its catalog title and its catalog description.
GROUPS = (
    ('INVARIANT', 'Invariants', 'Constitutional authority: core laws and architectural invariants.'),
    ('DOMAIN', 'Domain Authority', 'Normative contracts defining what each domain owns.'),
    ('FEATURE-EXECUTION', 'Feature Execution', 'Normative execution contracts for state mutations.'),
    ('SPEC', 'Specifications', 'Technical contracts, binding when incorporated by governing authority.'),
    ('STANDARD_OPERATING_PROCEDURES', 'Standard Operating Procedures', 'Procedures for development and operations.'),
    ('MAP', 'Interface Maps', 'Informative maps of interfaces and execution paths.'),
    ('REFERENCE', 'Reference', 'Developer vocabulary is normative; other references are informative.'),
    ('PRINCIPLES', 'Principles', 'Informative rationale for design decisions.'),
    ('self-hosting', 'Self-Hosting', 'Informative guidance for running an instance.'),
    ('TRACKING', 'Tracking', 'Reusable domain implementation plan template.'),
)
# docs/TRACKING is working state; only the domain plan template publishes.
PUBLISHABLE_TRACKING = frozenset({
    'TRACKING/DOMAIN_IMPLEMENTATION_PLAN_TEMPLATE.md',
})
PUBLIC_ROOTS = frozenset(prefix for prefix, _, _ in GROUPS if prefix != 'TRACKING')
PUBLISHABLE_ASSETS = ('assets/DOM-IDEN-001_Identity_Graph.svg',)
# The handbook reads as a sequence, so its sidebar and pager follow this order, not last-updated dates.
SELF_HOSTING_ORDER = (
    'README', 'before-you-begin', 'terms', 'good-to-learn',
    'part-1-accounts-and-domain', 'part-2-create-the-server', 'part-3-get-cth', 'part-4-describe-your-installation',
    'part-5-install-stages', 'part-6-first-use', 'part-7-keep-it-running', 'part-8-shut-down',
    'upgrades', 'recovery', 'troubleshooting', 'working-with-an-agent',
    'handbook-overview', 'configuration', 'reference-installation', 'fresh-database', 'operations',
)
# Guided installation is suspended (docs/self-hosting/upgrades.md#security-notices): these handbook
# pages stay in the repository but are not published, their old URLs redirect to the handbook's
# landing page, and that page says why. Restoring them is a publication decision, taken only once the
# guided procedure has been validated on an unaffected release; then empty this set.
INSTALL_SUSPENDED = frozenset({
    'before-you-begin', 'part-1-accounts-and-domain', 'part-2-create-the-server', 'part-3-get-cth',
    'part-4-describe-your-installation', 'part-5-install-stages', 'part-6-first-use',
    'reference-installation', 'fresh-database',
})
ID_PATTERN = re.compile(r'^((?:INV|DOM|FEAT|SPEC|SOP|MAP|REF|PRN)-[A-Z]+-\d+[A-Z]?)[_ ]')

# Use the same functional area names wherever a document family appears.
AREAS = {
    'CORE': 'Foundations', 'ARCHITECTURE': 'Architecture', 'CLASS': 'Classroom setup',
    'DB': 'Database', 'DEP': 'Deployment', 'DES': 'Design and accessibility',
    'DEVOPS': 'Developer workflows', 'DISPLAY': 'Display names', 'DOC': 'Documentation',
    'ECON': 'Economic policy', 'IDEN': 'Accounts and identity', 'INV': 'Architecture checks',
    'ITR': 'Reports and interpretation', 'JOB': 'Classroom jobs', 'LED': 'Ledger and balances',
    'OBL': 'Bills and insurance', 'OPERATIONS': 'Operations', 'OPS': 'Operations',
    'POL': 'Policies', 'STORE': 'Store and entitlements', 'PROD': 'Attendance, hall passes, and payroll',
    'PROJECT_PHILOSOPHY': 'Project philosophy', 'SEC': 'Security',
    'SECURITY_AND_PRIVACY': 'Security and privacy', 'STOR': 'Store and entitlements',
    'SUP': 'Support', 'TERM': 'Glossaries', 'TEST': 'Testing', 'TIME': 'Class time',
    'UI': 'Page rendering', 'ADV': 'Evidence and review', 'API': 'HTTP API',
    'DATABASE': 'Database', 'DEPLOYMENT': 'Deployment', 'SECURITY': 'Security',
    'TESTING': 'Testing',
}


def family(relative):
    match = ID_PATTERN.match(relative.name)
    return match[1].split('-')[1] if match else ''


def document_order(relative):
    if relative.parts[0] == 'self-hosting':
        return (0, SELF_HOSTING_ORDER.index(relative.stem), '', relative.name)
    match = ID_PATTERN.match(relative.name)
    if not match:
        return (1, 0, '', relative.name)
    number = match[1].rsplit('-', 1)[1]
    digits = number.rstrip('ABCDEFGHIJKLMNOPQRSTUVWXYZ')
    return (0, int(digits), number[len(digits):], relative.name)


def navigation_group(relative):
    if len(relative.parts) > 2:
        return relative.parent.as_posix(), AREAS.get(relative.parent.name, relative.parent.name.replace('_', ' ').title())
    code = family(relative)
    if code:
        folder = 'STORE' if code == 'STOR' else code
        return f'{relative.parts[0]}/{folder}', AREAS.get(code, code.title())
    return '', ''


def published_documents(docs: Path, suspended=INSTALL_SUSPENDED) -> list[Path]:
    """Allowlisted trees only; new working records and source assets stay private to the repo."""
    selected = []
    for path in sorted(docs.rglob('*.md')):
        relative = path.relative_to(docs)
        if relative.parts[0] == 'self-hosting' and relative.stem in suspended:
            continue
        if relative.parts[0] in PUBLIC_ROOTS or relative.as_posix() in PUBLISHABLE_TRACKING:
            if path.is_symlink() or not path.resolve().is_relative_to(docs.resolve()):
                raise ValueError(f'Documentation source escapes canonical tree: {relative}')
            selected.append(relative)
    return selected


def frontmatter(text):
    if text.startswith('---\n'):
        head, text = text[4:].split('\n---\n', 1)
        return yaml.safe_load(head) or {}, text.lstrip('\n')
    return {}, text


def h1(text):
    match = re.search(r'^# (.+)$', text, re.M)
    return match and match.group(1)


def area_order(path, title):
    return (Path(path).name != 'CORE', title)


def catalog_label(relative: Path, title: str) -> str:
    """The document's own h1, as "ID · Title" when its filename carries a document ID."""
    match = ID_PATTERN.match(relative.name)
    if not match:
        return title
    ident = match[1]
    return f"{ident} · {title[len(ident):].lstrip(':—– ') if title.startswith(ident) else title}"


def write_page(relative, metadata, body):
    """Write one Hugo page; README/index files and directory twins become section indexes."""
    target = SITE / 'content' / relative
    if relative.name in ('README.md', 'index.md'):
        target = target.with_name('_index.md')
    elif (DOCS / relative).with_suffix('').is_dir():
        target = target.with_suffix('') / '_index.md'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('---\n' + yaml.safe_dump(metadata, sort_keys=False) + '---\n\n' + body)


def route(relative: Path) -> str:
    path = relative.parent if relative.name in ('README.md', 'index.md') else relative.with_suffix('')
    return '/' + path.as_posix().strip('./') + '/' if path.as_posix() != '.' else '/'


def stage_documents(published):
    changed = set(subprocess.check_output(['git', 'diff', 'HEAD', '--name-only', '--', 'docs'], cwd=ROOT, text=True).split())
    titles = {}
    def page_order(relative):
        return (*area_order(*navigation_group(relative)), *document_order(relative))

    for weight, relative in enumerate(sorted(published, key=page_order), 1):
        metadata, body = frontmatter((DOCS / relative).read_text())
        title = h1(body) or relative.stem.replace('_', ' ')
        titles[relative] = title
        repo_path = f'docs/{relative.as_posix()}'
        updated = subprocess.check_output(['git', 'log', '-1', '--format=%cs', '--', repo_path], cwd=ROOT, text=True).strip()
        metadata.update(title=title, type='docs', weight=weight, canonicalSource=relative.as_posix(), source_h1=bool(h1(body)),
                        url=route(relative), sourceEditURL=EDIT_URL + relative.as_posix(),
                        last_updated='Uncommitted changes' if repo_path in changed or not updated else updated)
        if relative.parts[0] == 'self-hosting':
            if INSTALL_SUSPENDED and relative.stem == 'README':
                metadata.update(
                    installSuspended=True,
                    aliases=[f'/self-hosting/{stem}/' for stem in sorted(INSTALL_SUSPENDED)],
                    freshInstallRelease=json.loads((ROOT / 'migrations/fresh/supported_release.json').read_text())['tag'],
                    recommendedRelease=json.loads((ROOT / 'release/support.json').read_text())['recommended_for_operation'])
        if metadata['last_updated'] != 'Uncommitted changes':
            metadata['lastmod'] = metadata['last_updated']
        # Raw HTML bypasses Hugo render hooks; resolve explicitly published illustrations.
        for asset in PUBLISHABLE_ASSETS:
            body = body.replace(f'src="{os.path.relpath(DOCS / asset, (DOCS / relative).parent)}"', f'src="/docs/{asset}"')
        match = ID_PATTERN.match(relative.name)
        if match:
            body = arrange_document(body, match[1])
        write_page(relative, metadata, body)
    return titles


def stage_landing(group, weight):
    section = Path(group['path']) / '_index.md'
    target = SITE / 'content' / section
    metadata, body = frontmatter(target.read_text()) if target.exists() else ({}, '')
    write_page(section,
               {'title': group['title'], 'description': group.get('description', ''), **metadata,
                'linkTitle': group['title'], 'weight': weight, 'type': 'docs', 'browse': group['path']}, body)


def stage_navigation(published, titles):
    """Share one ordered tree between the sidebar, catalog and section landing pages."""
    write_page(Path('index.md'), {'title': 'Developer documentation', 'type': 'home', 'url': '/',
                                  'description': 'See how and why Classroom Token Hub was built this way.'}, '')
    tree = []
    for weight, (prefix, title, description) in enumerate(GROUPS, 1):
        subject = {'title': title, 'path': prefix + '/', 'description': description, 'areas': [], 'documents': []}
        areas = {}
        paths = sorted((p for p in published if p.parts[0] == prefix), key=document_order)
        for relative in paths:
            document = {'title': catalog_label(relative, titles[relative]), 'path': route(relative).lstrip('/')}
            area_path, label = navigation_group(relative)
            if area_path:
                area = areas.setdefault(area_path, {'title': label, 'path': area_path + '/', 'documents': []})
                if document['path'] != area['path']:
                    area['documents'].append(document)
            elif document['path'] != subject['path']:
                subject['documents'].append(document)

        subject['areas'] = sorted(areas.values(), key=lambda area: area_order(area['path'], area['title']))
        tree.append(subject)

        for area_weight, area in enumerate(subject['areas'], 1):
            stage_landing(area, area_weight)

        slug = title.lower().replace(' ', '-')
        write_page(Path('category') / f'{slug}.md',
                   {'title': title, 'type': 'docs', 'browse': subject['path'], 'description': description}, '')

        stage_landing(subject, weight)

    write_page(Path('documents.md'), {'title': 'All documents', 'type': 'docs',
                                      'url': '/documents/', 'layout': 'catalog'}, '')
    write_page(Path('category/_index.md'), {'title': 'Documentation categories', 'type': 'docs', 'layout': 'catalog'}, '')
    (SITE / 'data/navigation.yaml').write_text(yaml.safe_dump(tree, sort_keys=False))
    config = SITE / 'hugo.yaml'
    settings = yaml.safe_load(config.read_text())
    settings['menu']['main'] += [
        {'name': subject['title'], 'pageRef': '/' + subject['path'].rstrip('/'),
         'parent': 'browse', 'weight': weight}
        for weight, subject in enumerate(tree, 1)
    ]
    config.write_text(yaml.safe_dump(settings, sort_keys=False))


def stage_theme():
    shutil.copy2(HERE / 'hugo.yaml', SITE / 'hugo.yaml')
    (SITE / 'data').mkdir()
    (SITE / 'data/cth.yaml').write_text(yaml.safe_dump({
        'unpublished': sorted(f'self-hosting/{s}.md' for s in INSTALL_SUSPENDED),
        'source': EDIT_URL.replace('/edit/', '/blob/')}))
    for directory in ('layouts', 'assets'):
        shutil.copytree(HERE / directory, SITE / directory)
    (SITE / 'assets/js').mkdir(exist_ok=True)
    shutil.copy2(CACHE / 'tools/flexsearch.bundle.min.js', SITE / 'assets/js/flexsearch.bundle.min.js')
    (SITE / 'themes').mkdir()
    (SITE / 'themes/hextra').symlink_to(CACHE / 'hextra', target_is_directory=True)
    static = SITE / 'static'
    (static / 'assets/css').mkdir(parents=True)
    shutil.copytree(HERE / 'brand/fonts', static / 'assets/fonts')
    # The application's tab icon, so every CTH surface shows the same one.
    (static / 'assets/images').mkdir()
    shutil.copy2(ROOT / 'static/images/icon-192.png', static / 'assets/images/icon-192.png')
    for asset in PUBLISHABLE_ASSETS:
        (static / asset).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(DOCS / asset, static / asset)
    # Use current brand tokens/fonts and the existing Jinja wordmark macro.
    for name in ('tokens.css', 'fonts.css'):
        shutil.copy2(HERE / 'brand/css' / name, static / 'assets/css' / name)
    # SPEC-DES-001 §XIII: consume the public stylesheet without a divergent copy.
    shutil.copy2(ROOT / 'github-pages/style.css', static / 'assets/css/public.css')
    footers = re.findall(r'<footer\b.*?</footer>', (ROOT / 'github-pages/learnmore.html').read_text(), re.S)
    assert len(footers) == 1, 'The public reference must have exactly one footer'
    footer = footers[0].replace('href="./', 'href="https://classroomtokenhub.com/')
    footer = footer.replace('<span id="current-year"></span>', f'<span id="current-year">{date.today().year}</span>')
    (SITE / 'layouts/_partials/footer.html').write_text(footer)
    hero = Environment(loader=FileSystemLoader(ROOT / 'templates'), autoescape=True).get_template('macros/docs_hero.html').module.docs_hero
    (SITE / 'layouts/_partials/cth-hero.html').write_text(str(hero(
        'Developer documentation', 'See how and why Classroom Token Hub was built this way.')))
    (SITE / 'layouts/_partials/cth-catalog-hero.html').write_text(str(hero(
        'All documents', 'Explore the underlying rules, architecture, and operating procedures that power Classroom Token Hub.')))


def prepare():
    published = published_documents(DOCS)
    if not published or not PUBLISHABLE_TRACKING <= {p.as_posix() for p in published}:
        raise ValueError('Published documentation or deliberate tracking exceptions are missing')
    if SITE.exists():
        shutil.rmtree(SITE)
    SITE.mkdir(parents=True)
    stage_theme()
    stage_navigation(published, stage_documents(published))
    provenance = {
        'source_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'documents': {p.as_posix(): hashlib.sha256((DOCS / p).read_bytes()).hexdigest() for p in published},
    }
    (CACHE / 'corpus.json').write_text(json.dumps(provenance, indent=2) + '\n')
    return published


def main():
    published = prepare()
    start = time.monotonic()
    result = subprocess.run([str(HUGO), '--gc'], cwd=SITE, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    (CACHE / 'hugo-build.log').write_text(result.stdout)
    report = {'documents': len(published), 'exit_code': result.returncode, 'seconds': round(time.monotonic() - start, 2)}
    (CACHE / 'build-results.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))
    if result.returncode:
        raise SystemExit(result.stdout)


if __name__ == '__main__':
    main()
