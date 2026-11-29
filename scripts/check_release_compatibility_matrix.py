"""Check the release compatibility matrix in docs/self-hosting/upgrades.md.

The matrix tells self-hosters which earlier releases are known to upgrade into
a tagged release, which they can return to by redeploying old code alone, and
the database revision ("Alembic head") that release expects. This check needs
no database and makes no compatibility judgment of its own. It only verifies
what is mechanically derivable from git and the migration chain:

* a row naming a real tag resolves to a real commit, and that commit's
  migration chain has exactly the one head the row declares;
* a row marked "PENDING, not yet released" names a tag that does not
  actually exist yet. Once it does, update the row (remove the marker, and
  this check starts verifying its head like any other row) rather than
  leaving a tagged release permanently marked pending.

It does not and cannot check the Supported/Unverified/Unsupported/Prohibited
judgments themselves -- those describe compatibility evidence, not anything
derivable from the chain alone (see the matrix's own legend and surrounding
prose in upgrades.md).
"""
import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = "docs/self-hosting/upgrades.md"
SECTION_HEADING = "## Release compatibility matrix"
NEXT_HEADING = re.compile(r"^## ")
ROW = re.compile(r"^\|(?!\s*-)(.*)\|\s*$")
TAG = re.compile(r"`(v\d+\.\d+\.\d+)`")
HEAD = re.compile(r"`([0-9a-f]{8,})`")
PENDING = "PENDING, not yet released"


def git(*args, binary=False):
    out = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, check=False)
    if out.returncode:
        return None
    return out.stdout if binary else out.stdout.decode().strip()


def matrix_rows(text):
    """Each data row of the matrix table, as (tag_column, head_column) text."""
    rows = []
    in_section = False
    for line in text.splitlines():
        if line.strip() == SECTION_HEADING:
            in_section = True
            continue
        if not in_section:
            continue
        if NEXT_HEADING.match(line) and line.strip() != SECTION_HEADING:
            break
        match = ROW.match(line)
        if not match:
            continue
        columns = [c.strip() for c in match.group(1).split("|")]
        if len(columns) < 4 or columns[0] in {"Tagged release", "Status"}:
            continue
        rows.append((columns[0], columns[3]))
    return rows


def sole_head(revision_sources):
    """The single Alembic head of a set of revision files' source text, or None."""
    parents, revisions = set(), set()
    for source in revision_sources:
        revision, down = None, None
        for node in ast.parse(source).body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                if node.targets[0].id == "revision":
                    revision = ast.literal_eval(node.value)
                elif node.targets[0].id == "down_revision":
                    down = ast.literal_eval(node.value)
        if revision:
            revisions.add(revision)
            parents.update(down if isinstance(down, (list, tuple)) else [down] if down else [])
    heads = revisions - parents
    return heads.pop() if len(heads) == 1 else None


def check(rows, resolve_tag, chain_head, tag_exists):
    """Every problem with the matrix. Inputs are plain functions, so this is testable."""
    problems = []
    for tag_column, head_column in rows:
        tags = TAG.findall(tag_column)
        pending = PENDING in tag_column
        if not tags:
            continue  # the pre-boundary band row names a range, not one tag; nothing to resolve
        if len(tags) != 1:
            problems.append(f"row names more than one tag: {tag_column!r}")
            continue
        tag = tags[0]
        if pending:
            if tag_exists(tag):
                problems.append(
                    f"{tag} is marked {PENDING!r} but the tag now exists; "
                    "update the row (remove the marker and verify its head) instead of leaving it stale"
                )
            continue
        commit = resolve_tag(tag)
        if commit is None:
            problems.append(f"{tag} is named in the matrix but does not resolve as a git tag")
            continue
        heads = HEAD.findall(head_column)
        if len(heads) != 1:
            problems.append(f"{tag}'s row does not name exactly one Alembic head: {head_column!r}")
            continue
        declared_head = heads[0]
        actual_head = chain_head(tag)
        if actual_head != declared_head:
            problems.append(
                f"{tag}'s migration chain head is {actual_head!r}, not the matrix's declared {declared_head!r}"
            )
    return problems


def main():
    text = (ROOT / DOC).read_text(encoding="utf-8")
    rows = matrix_rows(text)
    if not rows:
        sys.exit(f"found no data rows under {SECTION_HEADING!r} in {DOC}")

    def resolve_tag(tag):
        return git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}")

    def tag_exists(tag):
        return resolve_tag(tag) is not None

    def chain_head(tag):
        listing = git("ls-tree", "--name-only", "-r", f"{tag}:migrations/versions") or ""
        sources = [git("show", f"{tag}:migrations/versions/{name}")
                   for name in listing.split() if name.endswith(".py")]
        return sole_head([s for s in sources if s])

    problems = check(rows, resolve_tag, chain_head, tag_exists)
    if problems:
        sys.exit("Release compatibility matrix check failed:\n" + "\n".join(problems))
    print(f"Release compatibility matrix in {DOC} agrees with tags and migration heads "
          f"({len(rows)} rows checked).")


if __name__ == "__main__":
    main()
