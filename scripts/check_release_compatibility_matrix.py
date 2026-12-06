"""Check the release compatibility matrix against release metadata (upgrades.md).

The matrix in ``docs/self-hosting/upgrades.md`` is the one place operators read which
releases can be upgraded from and rolled back to. This check needs no database and
covers only what can be verified mechanically. It fails unless:

* the matrix is present, has the expected columns, and lists releases in ascending order;
* its first row is the oldest supported release (``release/support.json``), an explicit
  support-lifecycle declaration: shipping a fresh-install bundle neither confers nor ends support;
* the supported fresh-install release (``migrations/fresh/supported_release.json``) is not older
  than that floor, so recommending a newer release for new installs never retires an older one;
* every tag at or after the floor has exactly one ``Released`` row, every ``Released``
  row has a tag, and a ``Pending`` row exists only for an untagged version, as the last row;
* each ``Released`` row's Alembic head is that tag's sole migration head, and a ``Pending``
  row's head is this checkout's sole head;
* every row's self-hosting designation is one of ``Supported``, ``Not yet validated`` or
  ``Validation withdrawn`` (SOP-DEP-002 §VII.B.5); a ``Supported`` designation carries an evidence
  link, a ``Pending`` row is ``Not yet validated``, and the supported fresh-install release is
  ``Supported``. A tag or a ``Released`` state never implies the designation;
* the recommended release for running installations (``recommended_for_operation`` in
  ``release/support.json``) is a ``Released`` (tagged) row, so the handbook never points at a release
  that cannot be downloaded yet; it is not ``Validation withdrawn``, is not older than the
  supported fresh-install release, and is named exactly once on the ``Recommended release for
  running installations`` line of the README and the handbook. Recommending it validates nothing:
  its upgrade entries keep their own statuses;
* every upgrade and rollback entry starts with one of the defined statuses, and a
  ``Supported`` entry carries an evidence link;
* no rollback entry offers a code-only return (``Supported`` or ``Unverified``) across a
  forward-only revision (``migrations/forward_only_register.txt``).

Whether two releases are compatible at runtime is NOT checked here. That needs rehearsal
evidence, which a reviewer reads from the linked records.
"""
import ast
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
MATRIX_DOC = "docs/self-hosting/upgrades.md"
DECLARATION = "migrations/fresh/supported_release.json"
SUPPORT = "release/support.json"
REGISTER = "migrations/forward_only_register.txt"
START, END = "<!-- release-compatibility-matrix:start -->", "<!-- release-compatibility-matrix:end -->"
COLUMNS = ["Release", "State", "Self-hosting", "Direct upgrade from", "Code-only rollback to", "Alembic head",
           "Recovery when code-only rollback is unavailable"]
ROW_STATES = {"Released", "Pending"}
STATUSES = ("Supported", "Unverified", "Unsupported", "Prohibited", "None")
OPERATION_DOCUMENTS = ("README.md", "docs/self-hosting/before-you-begin.md")
OPERATION_MARKER = re.compile(r"Recommended release for running installations:\*\*\s*\[?(v\d+\.\d+\.\d+)")
DESIGNATIONS = ("Supported", "Not yet validated", "Validation withdrawn")
DESIGNATION = re.compile(r"^\*\*([^*]+)\*\*")
VERSION = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
ENTRY = re.compile(r"^\*\*(\w+)\*\*")
CODE = re.compile(r"`([0-9a-z_]+)`")


def vkey(version):
    return tuple(int(p) for p in VERSION.fullmatch(version).groups())


def parse_matrix(text):
    """(rows, problems). Each row is a dict keyed by COLUMNS."""
    if text.count(START) != 1 or text.count(END) != 1:
        return [], [f"{MATRIX_DOC} must contain the matrix markers exactly once"]
    block = text.split(START, 1)[1].split(END, 1)[0]
    lines = [ln.strip() for ln in block.splitlines() if ln.strip().startswith("|")]
    if len(lines) < 3:
        return [], ["the matrix has no rows"]
    cells = lambda ln: [c.strip() for c in ln.strip("|").split("|")]
    if cells(lines[0]) != COLUMNS:
        return [], [f"matrix columns are {cells(lines[0])}, expected {COLUMNS}"]
    rows = []
    for ln in lines[2:]:
        values = cells(ln)
        if len(values) != len(COLUMNS):
            return [], [f"matrix row has {len(values)} cells, expected {len(COLUMNS)}: {ln}"]
        rows.append(dict(zip(COLUMNS, values)))
    return rows, []


def entries(cell):
    return [e.strip() for e in cell.split("<br>") if e.strip()]


def ancestors(revision, parents):
    """Every revision reachable from ``revision`` by following down_revision, itself included."""
    seen, stack = set(), [revision]
    while stack:
        rev = stack.pop()
        if rev in seen or rev is None:
            continue
        seen.add(rev)
        stack.extend(parents.get(rev, ()))
    return seen


def parse_revisions(sources):
    """{revision: (down_revisions...)} from revision files' source text."""
    parents = {}
    for source in sources:
        revision, down = None, None
        for node in ast.parse(source).body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                if node.targets[0].id == "revision":
                    revision = ast.literal_eval(node.value)
                elif node.targets[0].id == "down_revision":
                    down = ast.literal_eval(node.value)
        if revision:
            parents[revision] = tuple(down) if isinstance(down, (list, tuple)) else ((down,) if down else ())
    return parents


def sole_head(parents):
    heads = set(parents) - {p for ps in parents.values() for p in ps}
    return heads.pop() if len(heads) == 1 else None


def check(text, floor, tags, tag_heads, checkout_parents, forward_only, recommended=None, operating=None,
          documents=None):
    """Every problem with the matrix. Inputs are plain data, so each rule is testable.

    ``floor``: the oldest supported release. ``recommended``: the supported fresh-install release
    (defaults to ``floor``). ``tags``: every vX.Y.Z tag. ``tag_heads``: {tag: sole head at that tag, or None}.
    ``checkout_parents``: this checkout's revision graph. ``forward_only``: registered revisions.
    ``operating``: the recommended release for running installations (defaults to ``recommended``).
    ``documents``: {path: text} of the documents that must name ``operating``; None skips that rule.
    """
    rows, problems = parse_matrix(text)
    if problems:
        return problems
    versions = [r["Release"] for r in rows]
    for v in versions:
        if not VERSION.fullmatch(v):
            return [f"matrix release {v!r} is not a vX.Y.Z version"]
    if versions != sorted(versions, key=vkey) or len(set(versions)) != len(versions):
        problems.append(f"matrix releases must be unique and ascending: {versions}")
    if versions[0] != floor:
        problems.append(f"the matrix starts at {versions[0]}, not the oldest supported release {floor} ({SUPPORT})")
    recommended = recommended or floor
    if VERSION.fullmatch(recommended) and vkey(recommended) < vkey(floor):
        problems.append(f"the supported fresh-install release {recommended} is older than the oldest supported "
                        f"release {floor}; retire releases only by moving {SUPPORT} deliberately")
    by_version = {r["Release"]: r for r in rows}
    operating = operating or recommended
    if operating not in by_version:
        problems.append(f"the recommended release for running installations {operating} has no matrix row")
    else:
        if by_version[operating]["State"] != "Released":
            problems.append(f"the recommended release for running installations {operating} is not tagged yet; "
                            f"recommend it in the release record PR, after the tag exists")
        if by_version[operating]["Self-hosting"].startswith("**Validation withdrawn**"):
            problems.append(f"{operating} is Validation withdrawn, so it cannot be the recommended release "
                            f"for running installations")
        if VERSION.fullmatch(recommended) and vkey(operating) < vkey(recommended):
            problems.append(f"the recommended release for running installations {operating} is older than "
                            f"the supported fresh-install release {recommended}")
    for path, doc in (documents or {}).items():
        named = OPERATION_MARKER.findall(doc)
        if named != [operating]:
            problems.append(f"{path} must name {operating} once on its 'Recommended release for running "
                            f"installations' line, found {named}")
    in_scope = sorted((t for t in tags if VERSION.fullmatch(t) and vkey(t) >= vkey(floor)), key=vkey)
    for tag in in_scope:
        row = by_version.get(tag)
        if row is None:
            problems.append(f"tag {tag} has no matrix row")
        elif row["State"] != "Released":
            problems.append(f"{tag} is tagged, so its row must be Released, not {row['State']}")
    for i, row in enumerate(rows):
        v, state = row["Release"], row["State"]
        heads = CODE.findall(row["Alembic head"])
        head = heads[0] if heads else None
        if state not in ROW_STATES:
            problems.append(f"{v}: state {state!r} is not one of {sorted(ROW_STATES)}")
        elif state == "Released":
            if v not in tags:
                problems.append(f"{v} is marked Released but no tag {v} exists")
            elif tag_heads.get(v) != head:
                problems.append(f"{v}: matrix head {head} differs from the tag's sole head {tag_heads.get(v)}")
        else:
            if i != len(rows) - 1:
                problems.append(f"{v}: only the last row may be Pending")
            if head != sole_head(checkout_parents):
                problems.append(f"{v}: pending head {head} differs from this checkout's sole head "
                                f"{sole_head(checkout_parents)}; update the matrix with the migration")
        designation = DESIGNATION.match(row["Self-hosting"])
        designation = designation.group(1) if designation else None
        if designation not in DESIGNATIONS:
            problems.append(f"{v}: self-hosting designation must start with one of "
                            f"{', '.join(f'**{d}**' for d in DESIGNATIONS)}: {row['Self-hosting']!r}")
        elif designation == "Supported" and "](" not in row["Self-hosting"]:
            problems.append(f"{v}: a Supported self-hosting designation needs an evidence link")
        elif state == "Pending" and designation != "Not yet validated":
            problems.append(f"{v}: an untagged release is Not yet validated, not {designation}")
        if v == recommended and designation != "Supported":
            problems.append(f"{v} is the supported fresh-install release ({DECLARATION}), so its "
                            f"self-hosting designation must be Supported, not {designation}")
        for column in ("Direct upgrade from", "Code-only rollback to"):
            cell_entries = entries(row[column])
            if not cell_entries:
                problems.append(f"{v}: {column!r} is empty; say None if there is no target")
            for entry in cell_entries:
                status = ENTRY.match(entry)
                if not status or status.group(1) not in STATUSES:
                    problems.append(f"{v}: {column!r} entry must start with one of "
                                    f"{', '.join(f'**{s}**' for s in STATUSES)}: {entry!r}")
                    continue
                if status.group(1) == "Supported" and "](" not in entry:
                    problems.append(f"{v}: Supported entry in {column!r} needs an evidence link: {entry!r}")
                if column == "Code-only rollback to" and status.group(1) in ("Supported", "Unverified"):
                    # The target is the version written immediately after the status,
                    # e.g. "**Supported** v2.5.0 ([record](...v1.0.0.md))". Versions in
                    # evidence links or explanatory text are not targets.
                    named = re.match(r"\s+(v\d+\.\d+\.\d+)\b", entry[status.end():])
                    if not named:
                        problems.append(f"{v}: {status.group(1)} rollback entry must name its target "
                                        f"version right after the status: {entry!r}")
                    for target in VERSION.findall(named.group(1) if named else ""):
                        target_v = "v%s.%s.%s" % target
                        target_row = by_version.get(target_v)
                        if target_row is None:
                            problems.append(f"{v}: rollback target {target_v} has no matrix row")
                            continue
                        t_heads = CODE.findall(target_row["Alembic head"])
                        if head and t_heads:
                            crossed = (ancestors(head, checkout_parents) - ancestors(t_heads[0], checkout_parents)) & forward_only
                            if crossed:
                                problems.append(f"{v}: code-only rollback to {target_v} crosses forward-only "
                                                f"revision(s) {sorted(crossed)}; it must be None")
    return problems


def git(*args):
    out = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, check=False)
    return out.stdout.decode().strip() if out.returncode == 0 else None


def read_register(path):
    return {ln.split("#", 1)[0].strip() for ln in path.read_text().splitlines() if ln.split("#", 1)[0].strip()}


def main():
    support = json.loads((ROOT / SUPPORT).read_text())
    floor, operating = support["oldest_supported"], support.get("recommended_for_operation")
    recommended = json.loads((ROOT / DECLARATION).read_text())["tag"]
    tags = set((git("tag", "--list", "v*") or "").split())
    tag_heads = {}
    for tag in tags:
        if VERSION.fullmatch(tag) and vkey(tag) >= vkey(floor):
            listing = git("ls-tree", "--name-only", f"{tag}:migrations/versions") or ""
            sources = [git("show", f"{tag}:migrations/versions/{n}") for n in listing.split() if n.endswith(".py")]
            tag_heads[tag] = sole_head(parse_revisions([s for s in sources if s]))
    checkout = parse_revisions(p.read_text() for p in sorted((ROOT / "migrations/versions").glob("*.py")))
    problems = check((ROOT / MATRIX_DOC).read_text(encoding="utf-8"), floor, tags, tag_heads, checkout,
                     read_register(ROOT / REGISTER), recommended, operating,
                     {p: (ROOT / p).read_text(encoding="utf-8") for p in OPERATION_DOCUMENTS})
    if problems:
        sys.exit("Release compatibility matrix check failed:\n" + "\n".join(problems))
    print(f"Release compatibility matrix agrees with tags from {floor}, migration heads and the forward-only register.")


if __name__ == "__main__":
    main()
