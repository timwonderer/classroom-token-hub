"""Detection of workflows that let pull request code mint an OIDC identity token.

`id-token: write` lets a job request a cloud identity token (Google Cloud through Workload Identity
Federation, GitHub Pages). A job that runs on a pull request runs that pull request's code, so it
must never hold the permission. The rules, over one parsed workflow:

* the workflow-level `permissions` never grant `id-token: write`, nor `write-all`;
* in a workflow triggered by `pull_request` or `pull_request_target`, a job granting
  `id-token: write` (or `write-all`) carries an `if:` that excludes every such trigger. Only two whole
  expressions qualify: `github.event_name == '<other event>'` alternatives joined by `||`, or
  `github.event_name != '<event>'` terms joined by `&&` naming every PR trigger. Anything else, such
  as an exclusion inside an `||`, is a violation.

Factored out of the test so it can be fed a synthetic violation (SOP-TEST-003 §IX.A).
"""

from __future__ import annotations

import re
from pathlib import Path

PR_EVENTS = {"pull_request", "pull_request_target"}
_EQUALS_ONLY = re.compile(r"\s*github\.event_name\s*==\s*'([a-z_]+)'\s*(\|\|\s*github\.event_name\s*==\s*'([a-z_]+)'\s*)*")
_NOT_EQUALS_ONLY = re.compile(r"\s*github\.event_name\s*!=\s*'([a-z_]+)'\s*(&&\s*github\.event_name\s*!=\s*'([a-z_]+)'\s*)*")


def workflow_files(directory: Path) -> list[Path]:
    """Every workflow GitHub would run: both `.yml` and `.yaml`."""
    return sorted(p for p in directory.iterdir() if p.suffix in (".yml", ".yaml"))


def _grants_oidc(permissions) -> bool:
    if permissions == "write-all":
        return True
    return isinstance(permissions, dict) and permissions.get("id-token") == "write"


def _triggers(workflow: dict) -> set[str]:
    on = workflow.get(True, workflow.get("on"))  # PyYAML reads the key `on` as True
    if isinstance(on, str):
        return {on}
    return set(on or ())


def _excludes(condition: str, triggers: set[str]) -> bool:
    condition = condition.replace('"', "'")
    if "${{" in condition:
        # Text outside `${{ }}`, even a space, makes the whole `if:` an interpolated string, always truthy.
        wrapped = re.fullmatch(r"\$\{\{(.*)\}\}", condition, re.S)
        if not wrapped:
            return False
        condition = wrapped.group(1)
    condition = condition.strip()
    events = set(re.findall(r"'([a-z_]+)'", condition))
    if _EQUALS_ONLY.fullmatch(condition):
        return not events & PR_EVENTS
    if _NOT_EQUALS_ONLY.fullmatch(condition):
        return triggers <= events
    return False


def violations(workflow: dict) -> list[str]:
    found = []
    if _grants_oidc(workflow.get("permissions")):
        found.append("workflow-level permissions grant id-token: write")
    pr_triggers = _triggers(workflow) & PR_EVENTS
    if pr_triggers:
        for name, job in (workflow.get("jobs") or {}).items():
            if _grants_oidc(job.get("permissions")) and not _excludes(str(job.get("if", "")), pr_triggers):
                found.append(f"job {name} grants id-token: write and can run on {', '.join(sorted(pr_triggers))}")
    return found
