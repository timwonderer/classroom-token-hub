"""No job that can run pull request code holds `id-token: write`.

`deploy-status.yml` granted it to the whole workflow, so its pull-request `test` job could mint a
Google Cloud identity token. The permission now sits on `deploy` alone, which runs only on push and
manual dispatch. The guard's own rules are proved against near-miss workflows below.
"""

from pathlib import Path

import pytest
import yaml

from tests.guards.workflow_oidc_scope import violations, workflow_files

WORKFLOWS = workflow_files(Path(__file__).resolve().parent.parent / ".github" / "workflows")


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_no_pull_request_job_can_mint_an_oidc_token(path):
    assert violations(yaml.safe_load(path.read_text())) == []


def test_status_deploy_grants_oidc_to_the_deploy_job_only():
    workflow = yaml.safe_load((Path(__file__).resolve().parent.parent / ".github/workflows/deploy-status.yml").read_text())
    assert "id-token" not in workflow["permissions"]
    assert workflow["jobs"]["deploy"]["permissions"]["id-token"] == "write"
    assert "id-token" not in (workflow["jobs"]["test"].get("permissions") or {})


def _workflow(on, permissions=None, job_permissions=None, job_if=None):
    job = {"runs-on": "ubuntu-latest", "steps": []}
    if job_permissions is not None:
        job["permissions"] = job_permissions
    if job_if is not None:
        job["if"] = job_if
    workflow = {True: on, "jobs": {"deploy": job}}
    if permissions is not None:
        workflow["permissions"] = permissions
    return workflow


@pytest.mark.parametrize("workflow", [
    # The shape deploy-status.yml had: workflow-wide, with a pull_request trigger.
    _workflow({"push": None, "pull_request": None}, permissions={"contents": "read", "id-token": "write"}),
    _workflow({"push": None}, permissions={"id-token": "write"}),
    _workflow(["push", "pull_request"], permissions="write-all"),
    _workflow({"pull_request": None}, job_permissions={"id-token": "write"}),
    _workflow({"pull_request": None}, job_permissions="write-all", job_if="always()"),
    _workflow({"pull_request_target": None}, job_permissions={"id-token": "write"},
              job_if="github.event_name != 'pull_request'"),
    _workflow({"pull_request": None}, job_permissions={"id-token": "write"},
              job_if="github.event_name == 'push' || github.event_name == 'pull_request'"),
    _workflow({"pull_request": None}, job_permissions={"id-token": "write"},
              job_if="github.event_name == 'push' || github.actor == 'someone'"),
    # Review on #1913: an exclusion inside an OR, or OR-ed exclusions, still admit pull requests.
    _workflow({"pull_request": None}, job_permissions={"id-token": "write"},
              job_if="github.event_name != 'pull_request' || github.actor == 'dependabot[bot]'"),
    _workflow({"pull_request": None, "pull_request_target": None}, job_permissions={"id-token": "write"},
              job_if="github.event_name != 'pull_request' || github.event_name != 'pull_request_target'"),
    _workflow({"pull_request": None}, job_permissions={"id-token": "write"},
              job_if="!(github.event_name != 'pull_request')"),
    # Review on #1913: text outside `${{ }}` turns the condition into a non-empty string, always true.
    _workflow({"pull_request": None}, job_permissions={"id-token": "write"},
              job_if=" ${{ github.event_name == 'push' }}"),
    _workflow({"pull_request": None}, job_permissions={"id-token": "write"},
              job_if="${{ github.event_name == 'push' }}\n"),
], ids=["workflow-wide", "workflow-wide-push-only", "write-all", "job-no-if", "job-write-all-always",
        "excludes-wrong-pr-event", "equality-includes-pr", "unrecognised-condition",
        "exclusion-or-actor", "exclusions-or-ed", "negated-exclusion", "text-before-expression",
        "text-after-expression"])
def test_guard_reports_oidc_reachable_from_pull_requests(workflow):
    assert violations(workflow)


@pytest.mark.parametrize("job_if", [
    "github.event_name == 'push' || github.event_name == 'workflow_dispatch'",
    "${{ github.event_name == 'push' }}",
    "github.event_name != 'pull_request'",
])
def test_guard_accepts_a_job_that_never_runs_on_pull_requests(job_if):
    assert violations(_workflow({"push": None, "pull_request": None}, job_permissions={"id-token": "write"}, job_if=job_if)) == []


def test_guard_accepts_and_ed_exclusions_of_every_pr_trigger():
    workflow = _workflow({"pull_request": None, "pull_request_target": None}, job_permissions={"id-token": "write"},
                         job_if="github.event_name != 'pull_request' && github.event_name != 'pull_request_target'")
    assert violations(workflow) == []


def test_workflow_discovery_includes_yaml_and_yml(tmp_path):
    for name in ("a.yml", "b.yaml", "notes.md"):
        (tmp_path / name).write_text("")
    assert [p.name for p in workflow_files(tmp_path)] == ["a.yml", "b.yaml"]
