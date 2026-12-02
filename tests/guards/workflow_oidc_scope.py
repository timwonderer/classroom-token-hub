"""Detection of workflows that let pull request code mint an OIDC identity token.

`id-token: write` lets a job request a cloud identity token (Google Cloud through Workload Identity
Federation, GitHub Pages). A job that runs on a pull request runs that pull request's code, so it
must never hold the permission. The rules, over one parsed workflow:

* the workflow-level `permissions` never grant `id-token: write`, nor `write-all`;
* in a workflow triggered by `pull_request` or `pull_request_target`, a job granting
  `id-token: write` (or `write-all`) carries an `if:` that excludes every such trigger: either
  `github.event_name != '<trigger>'` for each, or only `github.event_name == '<other event>'`
  alternatives joined by `||`.

Factored out of the test so it can be fed a synthetic violation (SOP-TEST-003 §IX.A).
"""

from __future__ import annotations

import re

PR_EVENTS = {"pull_request", "pull_request_target"}
_EQUALS_ONLY = re.compile(r"\s*github\.event_name\s*==\s*'([a-z_]+)'\s*(\|\|\s*github\.event_name\s*==\s*'([a-z_]+)'\s*)*")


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
    condition = re.sub(r"^\$\{\{\s*|\s*\}\}$", "", condition.replace('"', "'").strip())
    if _EQUALS_ONLY.fullmatch(condition):
        return not set(re.findall(r"'([a-z_]+)'", condition)) & PR_EVENTS
    return all(re.search(rf"github\.event_name\s*!=\s*'{event}'", condition) for event in triggers)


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
